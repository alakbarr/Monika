# ==============================================================================
# File: tests/utils/test_chart_generator.py
# ==============================================================================

import io
import pytest
from datetime import datetime, timezone, timedelta

pytest.importorskip("matplotlib")
pytest.importorskip("mplfinance")
from monika.application.analytics.chart_generator import generate_candlestick_chart


def test_generate_candlestick_chart_valid():
    """Memastikan chart generator menghasilkan buffer PNG valid dari data OHLCV."""
    now = datetime.now(timezone.utc)
    ohlcv_rows = [
        {
            "timestamp": now - timedelta(hours=50 - i),
            "open": 2000.0 + i * 0.5,
            "high": 2005.0 + i * 0.5,
            "low": 1998.0 + i * 0.5,
            "close": 2003.0 + i * 0.5,
            "volume": 1500 + i * 10,
        }
        for i in range(50)
    ]

    buf = generate_candlestick_chart(
        ohlcv_rows=ohlcv_rows,
        symbol="XAUUSD",
        timeframe="H1",
        show_volume=True,
        show_ma=(20, 50),
    )

    assert isinstance(buf, io.BytesIO)
    data = buf.getvalue()
    assert len(data) > 1000  # PNG image binary size
    assert data[:8] == b"\x89PNG\r\n\x1a\n"  # PNG magic header


def test_generate_candlestick_chart_insufficient_data():
    """Memastikan ValueError dilempar jika data lilin kurang dari 2 baris."""
    with pytest.raises(ValueError):
        generate_candlestick_chart(
            ohlcv_rows=[{"open": 100, "high": 105, "low": 95, "close": 102}],
            symbol="EURUSD",
        )


def test_chart_generator_python_fallbacks_and_lazy_dark_style(monkeypatch, tmp_path):
    """Cover lazy DARK_STYLE lookup and matplotlib equity-curve fallbacks with Rust disabled."""
    import monika.application.analytics.chart_generator as cg_mod
    import monika.core.paths as paths_mod

    style = cg_mod.DARK_STYLE
    assert style is not None
    with pytest.raises(AttributeError):
        _ = getattr(cg_mod, "NON_EXISTENT_CHART_ATTR")

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)

    empty_buf, empty_path = cg_mod.generate_equity_curve_chart([], save_to_disk=False)
    assert empty_path is None and empty_buf.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"

    records = [
        {"time": "2026-09-01T00:00:00Z", "pnl": 100.0},
        {"time": "2026-09-02T00:00:00Z", "pnl": -50.0},
        {"time": "2026-09-03T00:00:00Z", "pnl": 150.0},
    ]
    buf, saved_path = cg_mod.generate_equity_curve_chart(records, save_to_disk=True)
    assert saved_path is not None and buf.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"
