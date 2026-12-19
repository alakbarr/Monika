# ==============================================================================
# File: tests/unit/application/analytics/test_rust_chart_renderer.py
# Description: Integrity, edge-case, and 100% FFI branch tests for Wave 6
#              zero-dependency pure-Rust PNG chart renderer.
# ==============================================================================

from __future__ import annotations

import io
import struct
import types
import zlib

import numpy as np
from PIL import Image

from monika.application.analytics.chart_generator import generate_equity_curve_chart
from monika.core.native import _charts_ffi, _ffi_loader


def _verify_png(data: bytes, expected_w: int, expected_h: int) -> None:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    idat_parts: list[bytes] = []
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])[0]
        assert (zlib.crc32(tag + payload) & 0xFFFFFFFF) == crc
        if tag == b"IDAT":
            idat_parts.append(payload)
        pos += 12 + length
    raw = zlib.decompress(b"".join(idat_parts))
    assert len(raw) == expected_h * (expected_w * 3 + 1)
    img = Image.open(io.BytesIO(data))
    img.verify()
    with Image.open(io.BytesIO(data)) as loaded:
        assert loaded.size == (expected_w, expected_h)


def _sample_panel(title: str = "XAUUSD H1", n: int = 40) -> dict:
    rng = np.random.default_rng(42)
    closes = 2000.0 + np.cumsum(rng.normal(0.0, 4.0, size=n))
    opens = closes + rng.normal(0.0, 1.5, size=n)
    highs = np.maximum(opens, closes) + rng.uniform(1.0, 4.0, size=n)
    lows = np.minimum(opens, closes) - rng.uniform(1.0, 4.0, size=n)
    vols = rng.uniform(100.0, 900.0, size=n)
    ema = closes.copy()
    ema[:5] = np.nan
    return {
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "volumes": vols,
        "title": title,
        "right_pad_bars": 12,
        "price_decimals": 2,
        "overlays": [{"values": ema, "color": (255, 193, 7), "thickness": 2, "dashed": True}],
        "zones": [
            {
                "start_bar": 5,
                "end_bar": 30,
                "price_low": float(lows.min()),
                "price_high": float(lows.min() + 3.0),
                "color": (38, 166, 154),
                "alpha": 65,
                "label": "BULL OB",
            }
        ],
        "hlines": [
            {"price": float(closes[-1] + i * 0.4), "label": f"L{i}", "dashed": i % 2 == 0, "color": (224, 227, 235)}
            for i in range(6)
        ],
        "markers": [
            {"bar_idx": 10, "kind": 0, "color": (255, 0, 255), "price": float(highs[10])},
            {"bar_idx": 15, "kind": 1, "color": (38, 166, 154), "price": float(lows[15])},
            {"bar_idx": 20, "kind": 2, "color": (239, 83, 80), "price": float(highs[20])},
            {"bar_idx": 25, "kind": 3, "color": (255, 215, 0), "price": float(closes[25])},
        ],
    }


def test_rust_candlestick_multi_tf_and_equity_pngs(tmp_path):
    panel = _sample_panel()
    png1 = _charts_ffi.render_candlestick_png_f64(panel, width=1024, height=600)
    assert png1 is not None and len(png1) < 200 * 1024
    _verify_png(png1, 1024, 600)

    png_empty = _charts_ffi.render_candlestick_png_f64({"title": "NO DATA"}, width=400, height=240)
    assert png_empty is not None
    _verify_png(png_empty, 400, 240)

    panels = [_sample_panel(f"XAUUSD {tf}", n=30) for tf in ("D1", "H4", "H1", "M15")]
    png4 = _charts_ffi.render_multi_tf_png_f64(panels, width=1280, height=800, header="MULTI-TF XAUUSD")
    assert png4 is not None and len(png4) < 250 * 1024
    _verify_png(png4, 1280, 800)

    eq = np.array([10000.0, 10150.0, 9980.0, 10300.0, 10200.0, 10500.0])
    png_eq = _charts_ffi.render_equity_png_f64(eq, width=1000, height=500, title="EQUITY")
    assert png_eq is not None and len(png_eq) < 200 * 1024
    _verify_png(png_eq, 1000, 500)

    buf_empty, path_empty = generate_equity_curve_chart([], title="EMPTY")
    assert path_empty is None
    _verify_png(buf_empty.getvalue(), 1000, 500)

    buf_full, _ = generate_equity_curve_chart([{"equity": float(v)} for v in eq], title="TEST EQ")
    _verify_png(buf_full.getvalue(), 1200, 640)


def test_charts_ffi_edge_and_error_branches(monkeypatch):
    _charts_ffi.register_signatures(types.SimpleNamespace())
    assert (
        _charts_ffi.render_candlestick_png_f64(
            {"opens": np.array([[1.0]]), "highs": np.array([1.0]), "lows": np.array([1.0]), "closes": np.array([1.0])}
        )
        is None
    )
    assert (
        _charts_ffi.render_candlestick_png_f64(
            {
                "opens": np.array([1.0, 2.0]),
                "highs": np.array([1.0]),
                "lows": np.array([1.0]),
                "closes": np.array([1.0]),
            }
        )
        is None
    )
    assert _charts_ffi.render_multi_tf_png_f64([]) is None
    assert (
        _charts_ffi.render_multi_tf_png_f64(
            [
                {
                    "opens": np.array([1.0, 2.0]),
                    "highs": np.array([1.0]),
                    "lows": np.array([1.0]),
                    "closes": np.array([1.0]),
                }
            ]
        )
        is None
    )
    assert _charts_ffi.render_equity_png_f64(np.array([[1.0]])) is None

    # Skip overlay with mismatched length cleanly
    p = _sample_panel(n=30)
    p["volumes"] = np.array([1.0])
    p["overlays"] = [{"values": np.array([1.0, 2.0]), "color": (255, 0, 0)}]
    p["title"] = ""
    png_ok = _charts_ffi.render_candlestick_png_f64(p, width=400, height=240)
    assert png_ok is not None

    # Two-pass -2 branch (valid retry + zero-needed fail)
    import ctypes as _ct

    state = {"n": 0}

    def _retry_ok(*args):
        wr = _ct.cast(args[5], _ct.POINTER(_ct.c_size_t))
        state["n"] += 1
        if state["n"] == 1:
            wr[0] = 64
            return -2
        wr[0] = 8
        return 0

    def _retry_zero(*args):
        wr = _ct.cast(args[5], _ct.POINTER(_ct.c_size_t))
        wr[0] = 0
        return -2

    def _fail(*_args):
        return -1

    monkeypatch.setattr(
        _ffi_loader, "_load_library", lambda: types.SimpleNamespace(monika_render_candlestick_png_f64=_retry_ok)
    )
    assert _charts_ffi.render_candlestick_png_f64({}) == b"\x00" * 8
    monkeypatch.setattr(
        _ffi_loader, "_load_library", lambda: types.SimpleNamespace(monika_render_candlestick_png_f64=_retry_zero)
    )
    assert _charts_ffi.render_candlestick_png_f64({}) is None
    monkeypatch.setattr(
        _ffi_loader,
        "_load_library",
        lambda: types.SimpleNamespace(
            monika_render_candlestick_png_f64=_fail,
            monika_render_multi_tf_png_f64=_fail,
            monika_render_equity_png_f64=_fail,
        ),
    )
    assert _charts_ffi.render_candlestick_png_f64({}) is None
    assert _charts_ffi.render_multi_tf_png_f64([{}]) is None
    assert _charts_ffi.render_equity_png_f64(None) is None

    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: None)
    assert _charts_ffi.render_candlestick_png_f64({}) is None
    assert _charts_ffi.render_multi_tf_png_f64([{}]) is None
    assert _charts_ffi.render_equity_png_f64(None) is None
