"""Phase 4B-1 unit tests for core CLI utility modules (100% stmt+branch)."""

from __future__ import annotations

import io
import json
import os
import runpy
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich import box
from rich.console import Console

import monika.interfaces.cli.doctor as doctor_mod
import monika.interfaces.cli.harness_audit as harness_audit_mod
import monika.interfaces.cli.onboarding_trader as onboarding_mod
import monika.interfaces.cli.platform_compat as platform_compat_mod
import monika.interfaces.cli.tui as tui_mod
import monika.interfaces.cli.tui_app as tui_app_pkg
import monika.interfaces.cli.width_budget as width_budget_mod
from monika.application.diagnostics.doctor import DiagnosticItem
from monika.interfaces.cli.analysis_tree import AnalysisCycleTree
from monika.interfaces.cli.busy_input import BusyInputBuffer, InputDelivery
from monika.interfaces.cli.completion import COMPLETION_SCRIPTS, emit_completion_script
from monika.interfaces.cli.formatters import (
    fmt_compact,
    fmt_lots,
    fmt_num,
    fmt_pct,
    fmt_price,
    fmt_side,
    fmt_usd,
    fmt_utc,
    glyph,
    is_ascii_only,
    rich_escape_brackets,
)
from monika.interfaces.cli.sparklines import bar_gauge, braille_sparkline
from monika.interfaces.cli.theme import get_theme


def test_busy_input_buffer_all_branches() -> None:
    buf = BusyInputBuffer()
    buf.submit("   ")
    assert buf.pending_count == 0
    assert not buf.has_pending
    assert buf.status_text == ""

    buf.submit("steer one")
    buf.submit("follow one", mode=InputDelivery.FOLLOW_UP)
    buf.submit("urgent", mode=InputDelivery.INTERRUPT)
    # Unknown mode hits the fallthrough branch after INTERRUPT check
    unknown_mode = getattr(InputDelivery, "UNKNOWN", "other")
    buf.submit("ignored", mode=unknown_mode)

    assert buf.pending_count == 3
    assert buf.has_pending
    assert "steer" in buf.status_text
    assert "queued" in buf.status_text

    assert buf.pop_steer() == "[INTERRUPT] urgent"
    assert buf.pop_all_steer() == ["steer one"]
    assert buf.pop_steer() is None

    assert buf.pop_followup() == "follow one"
    assert buf.pop_followup() is None

    buf.submit("f2", mode=InputDelivery.FOLLOW_UP)
    assert buf.pop_all_followup() == ["f2"]

    buf.submit("s2")
    buf.submit("f3", mode=InputDelivery.FOLLOW_UP)
    assert buf.dequeue_all() == ["s2", "f3"]
    assert buf.pending_count == 0

    buf.submit("s3")
    buf.clear()
    assert buf.status_text == ""


def test_completion_scripts_and_emit(capsys: pytest.CaptureFixture[str]) -> None:
    for shell in ("bash", "zsh", "fish", "powershell"):
        rc = emit_completion_script(shell)
        assert rc == 0
        out = capsys.readouterr().out
        assert out == COMPLETION_SCRIPTS[shell]

    rc_unknown = emit_completion_script("unknown-shell")
    assert rc_unknown == 0
    assert capsys.readouterr().out == ""


def test_doctor_render_report_json_and_tables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = doctor_mod.CliSystemDoctor(verbose=True)
    doc.diagnostics = [
        DiagnosticItem("Core", "DB", "OK", "Connected", details="sqlite ok"),
        DiagnosticItem("Core", "Env", "FIXED", "Created"),
        DiagnosticItem("Net", "Feed", "WARN", "Slow", details="latency 500ms"),
        DiagnosticItem("Meta", "Info", "INFO", "Nominal", details="ignored when ok"),
    ]
    assert doc.render_report(json_output=True) == 0
    payload_ok = json.loads(capsys.readouterr().out)
    assert payload_ok["healthy"] is True

    wide_console = Console(width=120, record=True)
    monkeypatch.setattr(doctor_mod, "get_console", lambda: wide_console)
    assert doc.render_report(json_output=False) == 0
    assert "SYSTEM HEALTHY" in wide_console.export_text()
    capsys.readouterr()

    doc_fail = doctor_mod.CliSystemDoctor(verbose=False)
    doc_fail.diagnostics = [
        DiagnosticItem("Core", "DB", "OK", "Connected", details="hidden detail"),
        DiagnosticItem("Broker", "MT5", "FAIL", "Disconnected", details="check terminal"),
    ]
    assert doc_fail.render_report(json_output=True) == 1
    payload_fail = json.loads(capsys.readouterr().out)
    assert payload_fail["healthy"] is False

    compact_console = Console(width=70, record=True)
    monkeypatch.setattr(doctor_mod, "get_console", lambda: compact_console)
    assert doc_fail.render_report(json_output=False) == 1
    compact_text = compact_console.export_text()
    assert "check terminal" in compact_text
    assert "hidden detail" not in compact_text


async def test_harness_audit_cli_async(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checks = [
        SimpleNamespace(check_id="C1", title="PassCheck", passed=True, detail="ok"),
        SimpleNamespace(check_id="C2", title="FailCheck", passed=False, detail="broken"),
    ]
    report_fail = SimpleNamespace(passed=1, checks=checks, duration_ms=12, all_passed=False)
    report_ok = SimpleNamespace(passed=1, checks=[checks[0]], duration_ms=5, all_passed=True)

    async def fake_basic() -> SimpleNamespace:
        return report_fail

    async def fake_full() -> SimpleNamespace:
        return report_ok

    monkeypatch.setattr(harness_audit_mod, "run_harness_audit", fake_basic)
    monkeypatch.setattr(harness_audit_mod, "run_full_harness_audit", fake_full)
    monkeypatch.setattr(harness_audit_mod, "report_to_json", lambda r: json.dumps({"passed": r.passed}))
    monkeypatch.setattr(harness_audit_mod, "ensure_utf8_streams", lambda: None)

    import monika.application.bootstrap as bootstrap_mod

    monkeypatch.setattr(bootstrap_mod, "ensure_risk_ports_registered", lambda: None)

    out_file = tmp_path / "sub" / "audit.json"
    monkeypatch.chdir(tmp_path)
    rc_strict = await harness_audit_mod.async_main(["--json", "--strict", "--output", str(out_file)])
    assert rc_strict == 1
    assert out_file.exists()
    assert json.loads(capsys.readouterr().out)["passed"] == 1

    rc_full = await harness_audit_mod.async_main(["--include-wiring"])
    assert rc_full == 0
    text_out = capsys.readouterr().out
    assert "[PASS] C1" in text_out

    rc_basic = await harness_audit_mod.async_main([])
    assert rc_basic == 0
    assert "[FAIL] C2" in capsys.readouterr().out


def test_harness_audit_sync_main_and_dunder_main(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.bootstrap as bootstrap_mod
    import monika.application.evals.harness_audit as eval_ha

    report_ok = SimpleNamespace(
        passed=1,
        checks=[SimpleNamespace(check_id="C1", title="PassCheck", passed=True, detail="ok")],
        duration_ms=5,
        all_passed=True,
    )

    async def fake_full() -> SimpleNamespace:
        return report_ok

    monkeypatch.setattr(eval_ha, "run_full_harness_audit", fake_full)
    monkeypatch.setattr(eval_ha, "report_to_json", lambda r: json.dumps({"passed": r.passed}))
    monkeypatch.setattr(platform_compat_mod, "ensure_utf8_streams", lambda: None)
    monkeypatch.setattr(bootstrap_mod, "ensure_risk_ports_registered", lambda: None)

    assert harness_audit_mod.main(["--include-wiring"]) == 0
    monkeypatch.setattr(sys, "argv", ["harness_audit", "--include-wiring"])
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("monika.interfaces.cli.harness_audit", run_name="__main__")
    assert exc_info.value.code == 0


def test_width_budget_and_responsive_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(width_budget_mod.shutil, "get_terminal_size", lambda fallback: os.terminal_size((120, 24)))
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=None)
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=True)
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=0)
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=100, columns=[]) == {}

    low_only = [width_budget_mod.ColumnSpec("note", "Note", 10, 20, priority=3, flex=1)]
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=50, columns=low_only) == {}

    exact_cols = [width_budget_mod.ColumnSpec("a", "A", 10, 20, priority=1, flex=0)]
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=12, columns=exact_cols) == {"a": 10}

    assert width_budget_mod.compute_progressive_width_budget(terminal_width=40)

    zero_flex = [
        width_budget_mod.ColumnSpec("a", "A", 4, 10, priority=1, flex=0),
        width_budget_mod.ColumnSpec("b", "B", 4, 10, priority=2, flex=0),
    ]
    assert width_budget_mod.compute_progressive_width_budget(terminal_width=70, columns=zero_flex) == {"a": 4, "b": 4}

    tbl = width_budget_mod.build_responsive_table(
        "Trades",
        [
            width_budget_mod.ColumnSpec("sym", "Sym", 5, 10, priority=1, flex=1),
            width_budget_mod.ColumnSpec("pnl", "PnL", 5, 10, priority=1, flex=1),
            width_budget_mod.ColumnSpec("note", "Note", 5, 10, priority=1, flex=1),
            width_budget_mod.ColumnSpec("desc", "Desc", 5, 10, priority=1, flex=1),
        ],
        [{"sym": "EURUSD", "pnl": "10", "note": "x", "desc": "y"}],
        console_width=100,
        justify_map={"sym": "left", "pnl": "right", "note": "center", "desc": "full"},
        style_map={"sym": "bold"},
        box_style=box.ROUNDED,
    )
    assert tbl is not None
    tbl2 = width_budget_mod.build_responsive_table("Empty", [], [], box_style="invalid")
    assert tbl2 is not None


def test_analysis_tree_missing_branches() -> None:
    tree = AnalysisCycleTree()
    tree.set_theme(get_theme("daylight"))
    assert tree.theme.name == "daylight"

    tree.complete_cycle()
    assert tree.history_cycles == []

    tree.update_step("macro", "running", duration_s=1.5)
    assert tree.cycle_data["steps"]["macro_brief"]["status"] == "running"

    tree.update_step("macro", "running", duration_s=1.5)

    tree.update_step(
        "macro", "completed", duration_s=None, input_tokens=500, output_tokens=200, token_history=[1.0, 2.0]
    )
    assert tree.cycle_data["steps"]["macro_brief"]["input_tokens"] == 500

    tree.complete_cycle(decision="BUY", outcome_details="ok")
    assert len(tree.history_cycles) == 1
    rendered = tree.render()
    assert "BUY" in rendered


def test_formatters_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MONIKA_ASCII_ONLY", raising=False)
    assert is_ascii_only() is False
    assert glyph("nonexistent_key") == ""
    assert glyph("step_completed", ascii_only=True) != ""
    assert glyph("step_completed", ascii_only=False) != ""

    for bad in (None, True, "", "abc", float("nan"), float("inf")):
        assert fmt_usd(bad, ascii_only=True) == "-"
        assert fmt_usd(bad, ascii_only=False) == "—"
        assert fmt_pct(bad, ascii_only=True) == "-"
        assert fmt_pct(bad, ascii_only=False) == "—"
        assert fmt_price(bad, ascii_only=True) == "-"
        assert fmt_lots(bad, ascii_only=False) == "—"
        assert fmt_num(bad, ascii_only=True) == "-"
        assert fmt_compact(bad, ascii_only=False) == "—"

    assert fmt_usd(0.001) == "$0.00"
    assert fmt_usd(-12.5, ascii_only=True) == "-$12.50"
    assert fmt_usd(-12.5, ascii_only=False) == "−$12.50"
    assert fmt_usd(1234.5, signed=True) == "+$1,234.50"
    assert fmt_usd(1234.5, signed=False, decimals=0) == "$1,235"

    assert fmt_pct(0.001) == "0.00%"
    assert fmt_pct(-1.25, ascii_only=True) == "-1.25%"
    assert fmt_pct(-1.25, ascii_only=False) == "−1.25%"
    assert fmt_pct(2.5, signed=True) == "+2.50%"
    assert fmt_pct(2.5, signed=False) == "2.50%"

    assert fmt_price(150.123, "EURUSD") == "150.12"
    assert fmt_price(1.12345, None) == "1.12345"
    assert fmt_price(1.12345, "XAUUSD") == "1.12"
    assert fmt_lots(0.25) == "0.25"
    assert fmt_num(1234.567, decimals=1) == "1,234.6"

    assert fmt_compact(-2_000_000_000, ascii_only=True) == "-2.0B"
    assert fmt_compact(2_500_000, ascii_only=False) == "2.5M"
    assert fmt_compact(-3_500, ascii_only=False) == "−3.5K"
    assert fmt_compact(42) == "42"

    assert fmt_side(None, ascii_only=True) == "-"
    assert fmt_side("", ascii_only=False) == "—"
    assert fmt_side("BUY", ascii_only=True) == "^ BUY"
    assert fmt_side("long", ascii_only=False) == "▲ BUY"
    assert fmt_side("SELL", ascii_only=True) == "v SELL"
    assert fmt_side("short", ascii_only=False) == "▼ SELL"
    assert fmt_side("HOLD") == "HOLD"

    assert fmt_utc(None) == "—"
    naive_dt = datetime(2026, 1, 2, 3, 4, 5)
    aware_dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert fmt_utc(naive_dt, include_date=True) == "2026-01-02 03:04:05 UTC"
    assert fmt_utc(aware_dt, include_date=False) == "03:04:05 UTC"
    assert fmt_utc("2026-01-02T03:04:05Z") == "03:04:05 UTC"
    assert fmt_utc("2026-01-02T03:04:05") == "03:04:05 UTC"
    assert fmt_utc("not-a-timestamp") == "not-a-timestamp"

    none_text: object = None
    assert rich_escape_brackets(none_text) == ""
    assert rich_escape_brackets("[NOMINAL]") == r"\[NOMINAL]"


def test_platform_compat_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat_mod.sys, "platform", "linux")
    platform_compat_mod.ensure_utf8_streams()
    assert platform_compat_mod.enable_windows_vt_mode() is True
    monkeypatch.setenv("COLORTERM", "")
    monkeypatch.setenv("TERM", "xterm")
    assert platform_compat_mod.detect_color_depth() == platform_compat_mod.ColorDepth.ANSI_256
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("LC_ALL", "")
    assert platform_compat_mod.detect_unicode_support() is True
    monkeypatch.setenv("LANG", "C")
    assert platform_compat_mod.detect_unicode_support() is False
    platform_compat_mod.apply_platform_fixes()

    monkeypatch.setattr(platform_compat_mod.sys, "platform", "win32")

    class BadReconfig:
        def reconfigure(self, **kwargs: object) -> None:
            raise OSError("cannot reconfigure")

    class HasBuffer:
        line_buffering = True
        buffer = io.BytesIO()

    class BadBuffer:
        line_buffering = True
        buffer = None

    monkeypatch.setattr(platform_compat_mod.sys, "stdout", BadReconfig())
    monkeypatch.setattr(platform_compat_mod.sys, "stderr", HasBuffer())
    monkeypatch.setattr(platform_compat_mod.sys, "stdin", BadReconfig())
    platform_compat_mod.ensure_utf8_streams()

    monkeypatch.setattr(platform_compat_mod.sys, "stdout", SimpleNamespace())
    monkeypatch.setattr(platform_compat_mod.sys, "stderr", BadBuffer())
    monkeypatch.setattr(platform_compat_mod.sys, "stdin", None)
    platform_compat_mod.ensure_utf8_streams()

    monkeypatch.setattr(platform_compat_mod.sys, "stdout", None)
    platform_compat_mod.ensure_utf8_streams()

    monkeypatch.setenv("COLORTERM", "truecolor")
    assert platform_compat_mod.detect_color_depth() == platform_compat_mod.ColorDepth.TRUECOLOR
    monkeypatch.setenv("COLORTERM", "")
    monkeypatch.setenv("TERM", "xterm-256color")
    assert platform_compat_mod.detect_color_depth() == platform_compat_mod.ColorDepth.ANSI_256
    monkeypatch.setenv("TERM", "dumb")
    assert platform_compat_mod.detect_color_depth() == platform_compat_mod.ColorDepth.MONO
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("WT_SESSION", "1")
    assert platform_compat_mod.detect_color_depth() == platform_compat_mod.ColorDepth.TRUECOLOR
    monkeypatch.delenv("WT_SESSION", raising=False)
    monkeypatch.setenv("TERM_PROGRAM", "other")
    assert platform_compat_mod.detect_color_depth() == platform_compat_mod.ColorDepth.ANSI_256

    monkeypatch.setenv("WT_SESSION", "1")
    assert platform_compat_mod.detect_unicode_support() is True
    monkeypatch.delenv("WT_SESSION", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    monkeypatch.delenv("ConEmuPID", raising=False)

    import ctypes

    fake_k32_ok = SimpleNamespace(
        GetConsoleOutputCP=lambda: 65001,
        GetStdHandle=lambda h: 1 if h == -11 else 0,
        GetConsoleMode=lambda h, mode_ref: True,
        SetConsoleMode=lambda h, mode: True,
    )
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=fake_k32_ok), raising=False)
    assert platform_compat_mod.detect_unicode_support() is True
    assert platform_compat_mod.enable_windows_vt_mode() is True

    fake_k32_no_mode = SimpleNamespace(
        GetConsoleOutputCP=lambda: 437,
        GetStdHandle=lambda h: 1,
        GetConsoleMode=lambda h, mode_ref: False,
        SetConsoleMode=lambda h, mode: False,
    )
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=fake_k32_no_mode), raising=False)
    assert platform_compat_mod.detect_unicode_support() is False
    assert platform_compat_mod.enable_windows_vt_mode() is True

    def raise_cp(*args: object) -> int:
        raise OSError("boom")

    fake_k32_err = SimpleNamespace(GetConsoleOutputCP=raise_cp, GetStdHandle=raise_cp)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=fake_k32_err), raising=False)
    assert platform_compat_mod.detect_unicode_support() is False
    assert platform_compat_mod.enable_windows_vt_mode() is False
    platform_compat_mod.apply_platform_fixes()


def test_sparklines_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_ASCII_ONLY", "true")
    s_ascii = braille_sparkline([1.0, 2.0, 3.0], width=5)
    assert len(s_ascii) == 5

    monkeypatch.setenv("MONIKA_ASCII_ONLY", "false")
    assert braille_sparkline([], width=0) == ""
    bad_vals: list[object] = ["bad", float("nan")]
    assert len(braille_sparkline(bad_vals, width=4)) == 4  # type: ignore-free test
    assert len(braille_sparkline([1e308, -1e308], width=3, ascii_only=False)) == 3
    assert len(braille_sparkline([1.0, 2.0, 3.0], width=2, ascii_only=True)) == 2

    t_gauge = SimpleNamespace(gauge_ok="g", gauge_warn="y", gauge_critical="r")
    t_rgb = SimpleNamespace(green="g2", yellow="y2", red="r2")
    bar1, c1 = bar_gauge(0.1, 1.0, width=4, theme=t_gauge)
    assert c1 == "g" and len(bar1) == 4
    bad_num: object = "bad"
    bar2, c2 = bar_gauge(bad_num, 1.0, width=4, theme=t_rgb)
    assert c2 == "g2" and bar2 == "░░░░"
    assert bar_gauge(5.0, 10.0, width=0)[0] == ""
    assert bar_gauge(6.0, 10.0, width=4)[1] == "#C49A45"
    assert bar_gauge(9.0, 10.0, width=4)[1] == "#8B261E"
    assert bar_gauge(1.0, 10.0, width=4, colors=("c1", "c2", "c3"))[1] == "c1"


def test_tui_facade_and_main(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    orig_url = tui_mod.DEFAULT_API_URL
    tui_mod.DEFAULT_API_URL = "http://localhost:9999"
    assert tui_app_pkg.DEFAULT_API_URL == "http://localhost:9999"
    tui_mod.DEFAULT_API_URL = orig_url

    tui_mod.custom_test_attr = "ok"
    assert tui_mod.custom_test_attr == "ok"

    monkeypatch.setattr(tui_app_pkg, "run_tui", lambda: called.append("ran"))
    runpy.run_module("monika.interfaces.cli.tui", run_name="__main__")
    assert called == ["ran"]


def test_onboarding_trader_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("monika.core.paths.get_base_dir", lambda: tmp_path)
    ob_default = onboarding_mod.TraderOnboarding()
    assert ob_default.base_dir == tmp_path

    ob = onboarding_mod.TraderOnboarding(base_dir=str(tmp_path))
    assert ob.load_profile() is None

    ob.profile_file.parent.mkdir(parents=True, exist_ok=True)
    ob.profile_file.write_text("{bad json", encoding="utf-8")
    assert ob.load_profile() is None

    from rich.prompt import Prompt

    for risk_choice, expected_app in [("1", "conservative"), ("2", "moderate"), ("3", "aggressive")]:
        answers = iter(["Alice", "1", risk_choice, "XAUUSD, EURUSD", "London"])
        monkeypatch.setattr(Prompt, "ask", lambda *a, **kw: next(answers))
        prof = ob.run_interview()
        assert prof.risk_appetite == expected_app

    loaded = ob.load_profile()
    assert loaded is not None and loaded.trader_name == "Alice"

    ob.soul_file.write_text("# TRADING SOUL\n\nIntro\n", encoding="utf-8")
    ob.sync_to_trading_soul(loaded)
    assert "## Trader Persona & Operational Context" in ob.soul_file.read_text(encoding="utf-8")

    ob.soul_file.write_text(
        "# TRADING SOUL\n\n## Trader Persona & Operational Context\nold\n\n## Next Section\nkeep me\n",
        encoding="utf-8",
    )
    ob.sync_to_trading_soul(loaded)
    soul_text = ob.soul_file.read_text(encoding="utf-8")
    assert "## Next Section" in soul_text and "keep me" in soul_text
