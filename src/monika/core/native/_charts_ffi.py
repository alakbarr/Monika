# ==============================================================================
# File: core/native/_charts_ffi.py
# Description: FFI bindings for Wave 6 zero-dependency pure-Rust PNG chart
#              renderer (1-panel candlestick+SMC, 2x2 multi-TF grid, equity curve).
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import as_contiguous_f64, bind_fast_fn

_VP = ctypes.c_void_p
_SZ = ctypes.c_size_t
_U8 = ctypes.c_uint8
_U32 = ctypes.c_uint32
_I32 = ctypes.c_int32
_F64 = ctypes.c_double


class CChartOverlayLine(ctypes.Structure):
    """C-ABI struct matching `charts::renderer::CChartOverlayLine`."""

    _fields_ = [
        ("values_ptr", _VP),
        ("r", _U8),
        ("g", _U8),
        ("b", _U8),
        ("thickness", _U8),
        ("dashed", _U8),
        ("_pad", _U8 * 3),
    ]


class CChartZoneRect(ctypes.Structure):
    """C-ABI struct matching `charts::renderer::CChartZoneRect`."""

    _fields_ = [
        ("start_bar", _U32),
        ("end_bar", _U32),
        ("price_low", _F64),
        ("price_high", _F64),
        ("r", _U8),
        ("g", _U8),
        ("b", _U8),
        ("alpha", _U8),
        ("_pad", _U8 * 4),
        ("label_ptr", _VP),
        ("label_len", _SZ),
    ]


class CChartHLine(ctypes.Structure):
    """C-ABI struct matching `charts::renderer::CChartHLine`."""

    _fields_ = [
        ("price", _F64),
        ("start_bar", _U32),
        ("end_bar", _U32),
        ("r", _U8),
        ("g", _U8),
        ("b", _U8),
        ("dashed", _U8),
        ("_pad", _U8 * 4),
        ("label_ptr", _VP),
        ("label_len", _SZ),
    ]


class CChartMarker(ctypes.Structure):
    """C-ABI struct matching `charts::renderer::CChartMarker`."""

    _fields_ = [
        ("bar_idx", _U32),
        ("kind", _U8),
        ("r", _U8),
        ("g", _U8),
        ("b", _U8),
        ("price", _F64),
    ]


class CChartCandlePanel(ctypes.Structure):
    """C-ABI struct matching `charts::renderer::CChartCandlePanel`."""

    _fields_ = [
        ("opens_ptr", _VP),
        ("highs_ptr", _VP),
        ("lows_ptr", _VP),
        ("closes_ptr", _VP),
        ("vols_ptr", _VP),
        ("n_bars", _SZ),
        ("right_pad_bars", _U32),
        ("show_volume", _U8),
        ("price_decimals", _U8),
        ("_pad", _U8 * 2),
        ("title_ptr", _VP),
        ("title_len", _SZ),
        ("overlays_ptr", _VP),
        ("n_overlays", _SZ),
        ("zones_ptr", _VP),
        ("n_zones", _SZ),
        ("hlines_ptr", _VP),
        ("n_hlines", _SZ),
        ("markers_ptr", _VP),
        ("n_markers", _SZ),
    ]


def register_signatures(lib: Any) -> None:
    """Register ctypes signatures for Wave 6 pure-Rust PNG chart renderers."""
    if hasattr(lib, "monika_render_candlestick_png_f64"):
        bind_fast_fn(lib, "monika_render_candlestick_png_f64", _I32, (_VP, _U32, _U32, _VP, _SZ, _VP))
    if hasattr(lib, "monika_render_multi_tf_png_f64"):
        bind_fast_fn(lib, "monika_render_multi_tf_png_f64", _I32, (_VP, _SZ, _U32, _U32, _VP, _SZ, _VP, _SZ, _VP))
    if hasattr(lib, "monika_render_equity_png_f64"):
        bind_fast_fn(lib, "monika_render_equity_png_f64", _I32, (_VP, _SZ, _U32, _U32, _VP, _SZ, _VP, _SZ, _VP))


def _bytes_ptr(text: str, keepalive: list[Any]) -> tuple[int, int]:
    raw = text.encode("ascii", errors="replace")
    if not raw:
        return 0, 0
    buf = (_U8 * len(raw)).from_buffer_copy(raw)
    keepalive.append(buf)
    return ctypes.addressof(buf), len(raw)


def _build_panel(spec: dict[str, Any], keepalive: list[Any]) -> Optional[CChartCandlePanel]:
    opens = spec.get("opens")
    highs = spec.get("highs")
    lows = spec.get("lows")
    closes = spec.get("closes")
    if opens is None or highs is None or lows is None or closes is None:
        n_bars = 0
        op = hp = lp = cp = 0
    else:
        po = as_contiguous_f64(opens, ndim=1)
        ph = as_contiguous_f64(highs, ndim=1)
        pl = as_contiguous_f64(lows, ndim=1)
        pc = as_contiguous_f64(closes, ndim=1)
        if po is None or ph is None or pl is None or pc is None:
            return None
        ao, op = po
        ah, hp = ph
        al, lp = pl
        ac, cp = pc
        n_bars = int(ac.size)
        if not (ao.size == ah.size == al.size == n_bars):
            return None
        keepalive.extend([ao, ah, al, ac])

    vols = spec.get("volumes")
    vp = 0
    show_vol = 0
    if vols is not None and n_bars > 0:
        pv = as_contiguous_f64(vols, ndim=1)
        if pv is not None and pv[0].size == n_bars:
            keepalive.append(pv[0])
            vp = pv[1]
            show_vol = 1

    title_ptr, title_len = _bytes_ptr(str(spec.get("title", "")), keepalive)

    ov_specs = spec.get("overlays") or ()
    ov_items: list[CChartOverlayLine] = []
    for ov in ov_specs:
        pov = as_contiguous_f64(ov["values"], ndim=1)
        if pov is None or pov[0].size != n_bars:
            continue
        keepalive.append(pov[0])
        r, g, b = ov.get("color", (255, 193, 7))
        ov_items.append(
            CChartOverlayLine(
                values_ptr=pov[1],
                r=int(r),
                g=int(g),
                b=int(b),
                thickness=int(ov.get("thickness", 1)),
                dashed=1 if ov.get("dashed", False) else 0,
            )
        )
    ov_ptr = 0
    if ov_items:
        ov_arr = (CChartOverlayLine * len(ov_items))(*ov_items)
        keepalive.append(ov_arr)
        ov_ptr = ctypes.addressof(ov_arr)

    z_specs = spec.get("zones") or ()
    z_items: list[CChartZoneRect] = []
    for z in z_specs:
        r, g, b = z.get("color", (38, 166, 154))
        lp_ptr, lp_len = _bytes_ptr(str(z.get("label", "")), keepalive)
        z_items.append(
            CChartZoneRect(
                start_bar=int(z["start_bar"]),
                end_bar=int(z["end_bar"]),
                price_low=float(z["price_low"]),
                price_high=float(z["price_high"]),
                r=int(r),
                g=int(g),
                b=int(b),
                alpha=int(z.get("alpha", 60)),
                label_ptr=lp_ptr,
                label_len=lp_len,
            )
        )
    z_ptr = 0
    if z_items:
        z_arr = (CChartZoneRect * len(z_items))(*z_items)
        keepalive.append(z_arr)
        z_ptr = ctypes.addressof(z_arr)

    hl_specs = spec.get("hlines") or ()
    hl_items: list[CChartHLine] = []
    for hl in hl_specs:
        r, g, b = hl.get("color", (224, 227, 235))
        lp_ptr, lp_len = _bytes_ptr(str(hl.get("label", "")), keepalive)
        hl_items.append(
            CChartHLine(
                price=float(hl["price"]),
                start_bar=int(hl.get("start_bar", 0)),
                end_bar=int(hl.get("end_bar", max(n_bars - 1, 0))),
                r=int(r),
                g=int(g),
                b=int(b),
                dashed=1 if hl.get("dashed", False) else 0,
                label_ptr=lp_ptr,
                label_len=lp_len,
            )
        )
    hl_ptr = 0
    if hl_items:
        hl_arr = (CChartHLine * len(hl_items))(*hl_items)
        keepalive.append(hl_arr)
        hl_ptr = ctypes.addressof(hl_arr)

    mk_specs = spec.get("markers") or ()
    mk_items: list[CChartMarker] = []
    for mk in mk_specs:
        r, g, b = mk.get("color", (255, 215, 0))
        mk_items.append(
            CChartMarker(
                bar_idx=int(mk["bar_idx"]),
                kind=int(mk.get("kind", 3)),
                r=int(r),
                g=int(g),
                b=int(b),
                price=float(mk["price"]),
            )
        )
    mk_ptr = 0
    if mk_items:
        mk_arr = (CChartMarker * len(mk_items))(*mk_items)
        keepalive.append(mk_arr)
        mk_ptr = ctypes.addressof(mk_arr)

    return CChartCandlePanel(
        opens_ptr=op,
        highs_ptr=hp,
        lows_ptr=lp,
        closes_ptr=cp,
        vols_ptr=vp,
        n_bars=n_bars,
        right_pad_bars=int(spec.get("right_pad_bars", 0)),
        show_volume=show_vol if spec.get("show_volume", True) else 0,
        price_decimals=int(spec.get("price_decimals", 2)),
        title_ptr=title_ptr,
        title_len=title_len,
        overlays_ptr=ov_ptr,
        n_overlays=len(ov_items),
        zones_ptr=z_ptr,
        n_zones=len(z_items),
        hlines_ptr=hl_ptr,
        n_hlines=len(hl_items),
        markers_ptr=mk_ptr,
        n_markers=len(mk_items),
    )


def _call_two_pass(fn: Any, call_fn: Any, initial_cap: int = 256 * 1024) -> Optional[bytes]:
    out_buf = (_U8 * initial_cap)()
    written = _SZ(0)
    rc = int(call_fn(fn, ctypes.addressof(out_buf), initial_cap, ctypes.addressof(written)))
    if rc == -2:
        needed = int(written.value)
        if needed <= 0:
            return None
        out_buf = (_U8 * needed)()
        rc = int(call_fn(fn, ctypes.addressof(out_buf), needed, ctypes.addressof(written)))
    if rc != 0:
        return None
    return bytes(out_buf[: int(written.value)])


def render_candlestick_png_f64(
    panel_spec: dict[str, Any],
    *,
    width: int = 1280,
    height: int = 720,
) -> Optional[bytes]:
    """Render a single-panel candlestick chart with volume, overlays, zones, hlines, and markers to PNG bytes."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_render_candlestick_png_f64"):
        return None
    keepalive: list[Any] = []
    panel = _build_panel(panel_spec, keepalive)
    if panel is None:
        return None
    fn = bind_fast_fn(lib, "monika_render_candlestick_png_f64", _I32, (_VP, _U32, _U32, _VP, _SZ, _VP))
    p_addr = ctypes.addressof(panel)
    return _call_two_pass(fn, lambda f, op, oc, ow: f(p_addr, int(width), int(height), op, oc, ow))


def render_multi_tf_png_f64(
    panel_specs: Sequence[dict[str, Any]],
    *,
    width: int = 1600,
    height: int = 1000,
    header: str = "",
) -> Optional[bytes]:
    """Render a 1..4 panel multi-timeframe grid chart in a single zero-Matplotlib Rust call."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_render_multi_tf_png_f64") or not (1 <= len(panel_specs) <= 4):
        return None
    keepalive: list[Any] = []
    panels: list[CChartCandlePanel] = []
    for spec in panel_specs:
        p = _build_panel(spec, keepalive)
        if p is None:
            return None
        panels.append(p)
    p_arr = (CChartCandlePanel * len(panels))(*panels)
    hdr_ptr, hdr_len = _bytes_ptr(header, keepalive)
    fn = bind_fast_fn(lib, "monika_render_multi_tf_png_f64", _I32, (_VP, _SZ, _U32, _U32, _VP, _SZ, _VP, _SZ, _VP))
    p_addr = ctypes.addressof(p_arr)
    n_p = len(panels)
    return _call_two_pass(
        fn, lambda f, op, oc, ow: f(p_addr, n_p, int(width), int(height), hdr_ptr, hdr_len, op, oc, ow)
    )


def render_equity_png_f64(
    equity: Optional[Any],
    *,
    width: int = 1200,
    height: int = 640,
    title: str = "EQUITY CURVE",
) -> Optional[bytes]:
    """Render an equity curve + smooth column-interpolated drawdown chart to PNG bytes."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_render_equity_png_f64"):
        return None
    keepalive: list[Any] = []
    if equity is None:
        eq_ptr, n_pts = 0, 0
    else:
        pe = as_contiguous_f64(np.asarray(equity, dtype=np.float64), ndim=1)
        if pe is None:
            return None
        keepalive.append(pe[0])
        eq_ptr = pe[1] if pe[0].size else 0
        n_pts = int(pe[0].size)
    t_ptr, t_len = _bytes_ptr(title, keepalive)
    fn = bind_fast_fn(lib, "monika_render_equity_png_f64", _I32, (_VP, _SZ, _U32, _U32, _VP, _SZ, _VP, _SZ, _VP))
    return _call_two_pass(fn, lambda f, op, oc, ow: f(eq_ptr, n_pts, int(width), int(height), t_ptr, t_len, op, oc, ow))


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "CChartCandlePanel",
    "CChartHLine",
    "CChartMarker",
    "CChartOverlayLine",
    "CChartZoneRect",
    "register_signatures",
    "render_candlestick_png_f64",
    "render_equity_png_f64",
    "render_multi_tf_png_f64",
]
