# ==============================================================================
# File: tests/interfaces/test_design_token_drift.py
# Description: Automated verification of W3C Design Token sync, WCAG 2.2 AA
#              contrast invariants, cross-language data formatters, terminal
#              color/ASCII fallbacks, and multi-resolution Textual TUI layout.
# ==============================================================================

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from monika.interfaces.cli.formatters import (
    fmt_lots,
    fmt_pct,
    fmt_price,
    fmt_usd,
    glyph,
    rich_escape_brackets,
)
from monika.interfaces.cli.generated_tokens import (
    ANSI16_FALLBACKS,
    CANONICAL_CHAPTERS,
    SHARED_GLYPHS,
    TOKEN_PALETTES,
    XTERM256_FALLBACKS,
)
from monika.interfaces.cli.sparklines import bar_gauge, braille_sparkline
from monika.interfaces.cli.theme import (
    THEMES,
    build_tui_css,
    get_theme,
    resolve_terminal_color_system,
)
from monika.interfaces.cli.tui_app.dashboard import TradingDashboard
from monika.interfaces.cli.tui_app.widgets import LiveTickerBanner

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)

    def _chan(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _chan(r) + 0.7152 * _chan(g) + 0.0722 * _chan(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def test_design_token_generator_zero_drift() -> None:
    """Ensure generated Web CSS/TS and TUI Python token artifacts have 0 drift."""
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "generate_design_tokens.py"), "--check"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Token drift detected: {res.stdout}\n{res.stderr}"


def test_wcag_aa_contrast_invariants() -> None:
    """Verify WCAG 2.2 AA contrast (>= 4.5:1) across Obsidian and Alabaster themes."""
    for theme_name in ("obsidian", "alabaster"):
        tokens = TOKEN_PALETTES[theme_name]
        for bg_key in ("surface/0", "surface/1"):
            bg = tokens[bg_key]
            for fg_key in (
                "text/primary",
                "text/secondary",
                "text/muted",
                "accent/primary",
                "status/profit",
                "status/loss",
                "status/warn",
                "status/info",
            ):
                fg = tokens[fg_key]
                ratio = _contrast_ratio(fg, bg)
                assert ratio >= 4.5, (
                    f"{theme_name} {fg_key} ({fg}) on {bg_key} ({bg}) "
                    f"has contrast {ratio:.2f}:1 < 4.5:1 WCAG AA minimum"
                )


def test_cross_language_formatter_fixtures() -> None:
    """Verify Python CLI formatters match the shared Web/TUI JSON fixture cases."""
    fixture_path = REPO_ROOT / "tests" / "fixtures" / "format_cases.json"
    cases = json.loads(fixture_path.read_text(encoding="utf-8"))

    for c in cases["usd"]:
        assert fmt_usd(c["value"], decimals=c["decimals"], signed=c["signed"]) == c["expected"]

    for c in cases["pct"]:
        assert fmt_pct(c["value"], decimals=c["decimals"], signed=c["signed"]) == c["expected"]

    for c in cases["price"]:
        assert fmt_price(c["value"], c["symbol"]) == c["expected"]

    for c in cases["lots"]:
        assert fmt_lots(c["value"]) == c["expected"]


def test_terminal_color_and_ascii_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify 256-color, 16-color, NO_COLOR, and ASCII-only fallbacks."""
    for theme_name, mapping in XTERM256_FALLBACKS.items():
        assert theme_name in ("obsidian", "alabaster", "high_contrast")
        for tok_key, xterm_tok in mapping.items():
            assert "/" in tok_key
            assert xterm_tok.startswith("color(") and xterm_tok.endswith(")")

    for theme_name, mapping in ANSI16_FALLBACKS.items():
        assert theme_name in ("obsidian", "alabaster", "high_contrast")
        for tok_key, ansi_tok in mapping.items():
            assert "/" in tok_key
            assert isinstance(ansi_tok, str) and len(ansi_tok) > 0

    t_256 = get_theme("obsidian", color_system="256")
    assert t_256.background.startswith("color(")
    assert t_256.profit.startswith("color(")

    t_16 = get_theme("obsidian", color_system="16")
    assert not t_16.background.startswith("#")

    monkeypatch.setenv("NO_COLOR", "1")
    assert resolve_terminal_color_system() == "no_color"
    css_nc = build_tui_css(get_theme("obsidian", color_system="no_color"))
    assert "border: double" not in css_nc

    monkeypatch.setenv("MONIKA_ASCII_ONLY", "1")
    for g_name in SHARED_GLYPHS:
        val = glyph(g_name)
        assert val.isascii(), f"Glyph {g_name} returned non-ASCII '{val}' when MONIKA_ASCII_ONLY=1"

    spark_ascii = braille_sparkline([1.0, 2.0, 3.0, 2.5, 4.0], width=8)
    assert spark_ascii.isascii()
    gauge_ascii, _ = bar_gauge(50.0, 100.0, width=10)
    assert "#" in gauge_ascii and "-" in gauge_ascii


def test_canonical_5_chapters_contract() -> None:
    """Verify the 5 canonical chapters are defined identically."""
    assert len(CANONICAL_CHAPTERS) == 5
    romans = [c["roman"] for c in CANONICAL_CHAPTERS]
    shortcuts = [c["shortcut"] for c in CANONICAL_CHAPTERS]
    labels = [c["label"] for c in CANONICAL_CHAPTERS]
    assert romans == ["I", "II", "III", "IV", "V"]
    assert shortcuts == ["1", "2", "3", "4", "5"]
    assert labels == ["I. Capital", "II. Journal", "III. Risk", "IV. Lab", "V. Atelier"]


def test_rich_escape_brackets_preserves_status_badges() -> None:
    """Verify status badges with brackets are escaped so Rich does not strip them."""
    escaped = rich_escape_brackets("[NOMINAL] [PAPER·AUTO] [HALTED]")
    assert r"\[NOMINAL]" in escaped
    assert r"\[PAPER·AUTO]" in escaped
    assert r"\[HALTED]" in escaped


@pytest.mark.asyncio
@pytest.mark.parametrize("term_size", [(80, 24), (100, 30), (120, 40), (200, 60)])
async def test_tui_pilot_multi_size_layout(term_size: tuple[int, int], monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify TUI renders cleanly across 80x24, 100x30, 120x40, and 200x60 without swallowed tags."""
    app = TradingDashboard(standalone=True)
    monkeypatch.setattr(app, "_fetch_overview_data", _dummy_overview_payload)

    async with app.run_test(size=term_size) as pilot:
        await app.refresh_data()
        await pilot.pause()

        ticker = app.query_one("#ticker", LiveTickerBanner)
        rendered_ticker = str(ticker.render())
        assert "[NOMINAL]" in rendered_ticker
        assert "$-" not in rendered_ticker, "Negative USD must be formatted as -$X.XX, never $-X.XX"

        # Test 1-5 chapter navigation parity
        await pilot.press("3")
        await pilot.pause()
        from textual.widgets import DataTable, TabbedContent

        assert app.query_one("#main_tabs", TabbedContent).active == "tab_risk"
        risk_table = app.query_one("#risk_table", DataTable)
        assert len(risk_table.columns) == 4
        assert risk_table.row_count > 0


async def _dummy_overview_payload() -> dict:
    return {
        "source": "test",
        "overview": {
            "kill_switch": False,
            "system_paused": False,
            "auto_execute": True,
            "open_real_positions": 0,
            "open_paper_positions": 1,
            "daily_pnl": -25.50,
            "daily_pnl_pct": -0.25,
            "vix": 15.2,
        },
        "positions": [
            {
                "id": "101",
                "type": "PAPER",
                "symbol": "EURUSD",
                "direction": "BUY",
                "volume": 0.1,
                "entry_price": 1.08452,
                "sl": 1.08100,
                "tp": 1.09100,
                "pnl": -25.50,
            }
        ],
        "activity": [],
        "tokens": {
            "total_cached_tokens": 1200,
            "total_input_tokens": 2400,
            "total_output_tokens": 600,
            "total_cost_usd": 0.042,
        },
        "performance": {"total_trades": 12, "win_rate": 58.3, "profit_factor": 1.62, "consecutive_losses": 0},
        "signals": [],
        "scorecard": {
            "checks": {
                "max_daily_drawdown": {
                    "passed": True,
                    "current_value": "OK",
                    "limit_value": "Daily drawdown 0.25% within 3.00% protocol ceiling [check_id=dd_01]",
                },
                "kill_switch_disarmed": {
                    "passed": True,
                    "current_value": "OK",
                    "limit_value": "Kill switch is disarmed",
                },
            }
        },
        "yields": {},
        "fear_greed": {},
        "calendar": [],
    }
