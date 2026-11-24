# ==============================================================================
# File: tests/unit/interfaces/cli/test_phase4b2_overlays.py
# Description: 100% stmt+branch coverage tests for cli/overlays/
# ==============================================================================

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, Input, OptionList
from textual.widgets.option_list import Option

from monika.interfaces.cli.overlays import (
    ApprovalModalScreen,
    CommandPaletteModalScreen,
    HelpModalScreen,
    PluginInstallModalScreen,
)
from monika.interfaces.cli.theme import get_theme


class _OverlayHostApp(App[Any]):
    def __init__(self, screen: Any, *, with_theme: bool = True) -> None:
        super().__init__()
        self._target_screen = screen
        if with_theme:
            self.theme_pack = get_theme()
        self.results: list[Any] = []

    def compose(self) -> ComposeResult:
        return []

    def on_mount(self) -> None:
        self.push_screen(self._target_screen, callback=self.results.append)


def test_approval_modal_parse_expires_and_non_dict_params() -> None:
    screen = ApprovalModalScreen({"id": "a1", "params": "not-a-dict", "expires_at": 12345})
    assert screen.params == {}
    assert screen._expires_at_ts == 12345.0

    assert ApprovalModalScreen._parse_expires_at(None) is None
    assert ApprovalModalScreen._parse_expires_at(100) == 100.0
    assert ApprovalModalScreen._parse_expires_at("2026-01-01T00:00:00Z") is not None
    assert ApprovalModalScreen._parse_expires_at("not-iso") is None
    assert ApprovalModalScreen._parse_expires_at([]) is None


def test_approval_modal_unmounted_error_paths_and_tick_ttl() -> None:
    screen = ApprovalModalScreen({"id": "a2", "expires_at": time.time() + 60})
    dismissed: list[Any] = []

    def record_dismiss(res: Any = None) -> None:
        dismissed.append(res)

    setattr(screen, "dismiss", record_dismiss)
    setattr(screen, "set_interval", lambda interval, cb: "fake_timer")

    # on_mount without mounted DOM triggers suppressed branch + sets _ttl_timer
    screen.on_mount()
    assert screen._ttl_timer == "fake_timer"

    # _active_theme without mounted app triggers suppressed branch
    assert screen._active_theme() == get_theme()

    # _tick_ttl with _expires_at_ts=None
    screen._expires_at_ts = None
    screen._tick_ttl()

    # _tick_ttl with positive remaining but unmounted DOM triggers suppressed branch
    screen._expires_at_ts = time.time() + 60
    screen._tick_ttl()

    # _tick_ttl expired with _ttl_timer=None
    screen._expires_at_ts = time.time() - 5
    screen._ttl_timer = None
    screen._tick_ttl()
    assert dismissed[-1] == "deny"

    # _tick_ttl expired with real stoppable timer
    stopped: list[bool] = []

    class _FakeTimer:
        def stop(self) -> None:
            stopped.append(True)

    screen._ttl_timer = _FakeTimer()
    screen._tick_ttl()
    assert stopped == [True]
    assert dismissed[-1] == "deny"

    # Unknown button id does not dismiss
    class _Btn:
        id = "unknown"

    class _Evt:
        button = _Btn()

    before = len(dismissed)
    screen.on_button_pressed(_Evt())
    assert len(dismissed) == before


@pytest.mark.asyncio
async def test_approval_modal_compose_all_branches_and_ttl_live() -> None:
    # 1. Full action (sell, bad risk_usd, future expires_at) with theme_pack
    screen_full = ApprovalModalScreen(
        {
            "action_id": "act-full",
            "description": "Sell [XAUUSD]",
            "expires_at": time.time() + 30,
            "params": {
                "symbol": "XAUUSD",
                "direction": "sell",
                "volume": 0.25,
                "entry_price": 2350.5,
                "sl": 2360.0,
                "tp": 2330.0,
                "risk_usd": "invalid-risk",
            },
        }
    )
    app1 = _OverlayHostApp(screen_full, with_theme=True)
    async with app1.run_test() as pilot:
        await pilot.pause()
        screen_full._tick_ttl()
        await pilot.click("#btn_allow_once")
        await pilot.pause()
    assert app1.results == ["allow_once"]

    # 2. Buy direction without symbol + valid risk_usd string
    screen_buy = ApprovalModalScreen(
        {
            "id": "act-buy",
            "params": {
                "direction": "buy",
                "risk_usd": "$150.00",
            },
        }
    )
    app2 = _OverlayHostApp(screen_buy, with_theme=False)
    async with app2.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app2.results == ["deny"]

    # 2b. Symbol only (direction/volume/entry/sl/tp/risk_usd all None)
    screen_sym = ApprovalModalScreen({"id": "act-sym", "params": {"symbol": "EURUSD"}})
    app2b = _OverlayHostApp(screen_sym, with_theme=False)
    async with app2b.run_test() as pilot:
        await pilot.pause()
        await pilot.press("1")
        await pilot.pause()
    assert app2b.results == ["allow_once"]

    # 3. Entry only (symbol/direction/volume/sl/tp/risk_usd all None) + empty action
    screen_entry = ApprovalModalScreen({"id": "act-entry", "params": {"entry_price": 1.1}})
    app3 = _OverlayHostApp(screen_entry, with_theme=False)
    async with app3.run_test() as pilot:
        await pilot.pause()
        await pilot.press("2")
        await pilot.pause()
    assert app3.results == ["allow_session"]

    screen_empty = ApprovalModalScreen({"id": "act-none"})
    app4 = _OverlayHostApp(screen_empty, with_theme=False)
    async with app4.run_test() as pilot:
        await pilot.pause()
        await pilot.press("3")
        await pilot.pause()
    assert app4.results == ["deny"]


@pytest.mark.asyncio
async def test_help_modal_interactions() -> None:
    screen1 = HelpModalScreen()
    app1 = _OverlayHostApp(screen1)
    async with app1.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        # Non-matching button id does not dismiss
        screen1.on_button_pressed(Button.Pressed(Button("Other", id="other_btn")))
        assert app1.results == []
        screen1.query_one("#btn_close", Button).press()
        await pilot.pause()
    assert app1.results == [None]

    screen2 = HelpModalScreen()
    app2 = _OverlayHostApp(screen2)
    async with app2.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app2.results == [None]


@pytest.mark.asyncio
async def test_command_palette_interactions() -> None:
    # 1. Filter, empty filter, submit highlighted option, escape
    screen1 = CommandPaletteModalScreen()
    app1 = _OverlayHostApp(screen1, with_theme=True)
    async with app1.run_test() as pilot:
        await pilot.pause()
        inp = screen1.query_one("#palette_input", Input)
        opts = screen1.query_one("#palette_options", OptionList)
        assert opts.option_count == len(screen1.PALETTE_COMMANDS)

        # Filter to pause
        screen1.on_input_changed(Input.Changed(inp, "pause"))
        assert opts.option_count >= 1
        opts.highlighted = 0
        screen1.on_input_submitted(Input.Submitted(inp, "pause"))
        await pilot.pause()
    assert app1.results == ["pause"]

    # 2. Empty filter restores all, option_count==0 fallback (with text and empty), option selected
    screen2 = CommandPaletteModalScreen()
    app2 = _OverlayHostApp(screen2, with_theme=False)
    async with app2.run_test() as pilot:
        await pilot.pause()
        inp = screen2.query_one("#palette_input", Input)
        opts = screen2.query_one("#palette_options", OptionList)

        screen2.on_input_changed(Input.Changed(inp, ""))
        assert opts.option_count == len(screen2.PALETTE_COMMANDS)

        # No matches -> submit raw text
        screen2.on_input_changed(Input.Changed(inp, "zzz_no_match"))
        assert opts.option_count == 0
        screen2.on_input_submitted(Input.Submitted(inp, "custom_cmd"))
        await pilot.pause()
    assert app2.results == ["custom_cmd"]

    # 3. Option selected event (with id and without id) & escape dismiss
    screen3 = CommandPaletteModalScreen()
    app3 = _OverlayHostApp(screen3)
    async with app3.run_test() as pilot:
        await pilot.pause()
        opts = screen3.query_one("#palette_options", OptionList)
        screen3.on_option_list_option_selected(OptionList.OptionSelected(opts, Option("Test", id="help"), 0))
        await pilot.pause()
    assert app3.results == ["help"]

    screen4 = CommandPaletteModalScreen()
    app4 = _OverlayHostApp(screen4)
    async with app4.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app4.results == [None]


@pytest.mark.asyncio
async def test_plugin_install_modal_interactions(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.interfaces.cli.overlays.plugin_install_modal as pim

    catalog = [
        {"name": "P1", "package": "pkg-one", "category": "cat1"},
        {"name": "P2", "package": "pkg-two", "category": "cat2"},
        {"name": "P3", "package": "pkg-three", "category": "cat3"},
        {"name": "P4", "package": "pkg-four", "category": "cat4"},
    ]
    monkeypatch.setattr(pim, "get_community_catalog", lambda: catalog)

    # Unmounted _active_theme fallback
    unmounted = PluginInstallModalScreen()
    assert unmounted._active_theme() == get_theme()

    # Empty catalog presets (len < 1..4 branches)
    unmounted.catalog = []
    unmounted.action_select_preset_1()
    unmounted.action_select_preset_2()
    unmounted.action_select_preset_3()
    unmounted.action_select_preset_4()

    # Full run_test with presets, validation errors, pip success & failure, busy guard, cancel
    screen = PluginInstallModalScreen()
    app = _OverlayHostApp(screen, with_theme=True)

    pip_calls: list[str] = []

    def fake_validate(pkg: str) -> tuple[bool, str]:
        if pkg == "bad!pkg":
            return False, "invalid name"
        return True, ""

    def fake_install(pkg: str) -> tuple[bool, str]:
        pip_calls.append(pkg)
        if pkg == "fail-pkg":
            return False, "ERROR: boom\ndetail line"
        return True, "Collecting pkg\nSuccessfully installed pkg-1.0"

    monkeypatch.setattr(pim, "validate_package_spec", fake_validate)
    monkeypatch.setattr(pim, "run_pip_install", fake_install)

    async with app.run_test() as pilot:
        await pilot.pause()
        inp = screen.query_one("#pkg_input", Input)

        # Presets 1..4
        screen.action_select_preset_1()
        assert inp.value == "pkg-one"
        screen.action_select_preset_2()
        assert inp.value == "pkg-two"
        screen.action_select_preset_3()
        assert inp.value == "pkg-three"
        screen.action_select_preset_4()
        assert inp.value == "pkg-four"

        # Empty input
        inp.value = "   "
        await screen._execute_install()

        # Invalid spec
        inp.value = "bad!pkg"
        await screen._execute_install()

        # Busy guard
        screen._is_busy = True
        await screen._execute_install()
        screen._is_busy = False

        # Pip failure via submit
        inp.value = "fail-pkg"
        await screen.on_input_submitted(Input.Submitted(inp, "fail-pkg"))

        # Unknown button id ignored
        await screen.on_button_pressed(Button.Pressed(Button("Other", id="other")))

        # Pip success via button press
        inp.value = "pkg-one"
        await screen.on_button_pressed(Button.Pressed(Button("Install", id="btn_run_install")))

        # Close via button
        await screen.on_button_pressed(Button.Pressed(Button("Close", id="btn_close_install")))
        await pilot.pause()

    assert pip_calls == ["fail-pkg", "pkg-one"]
    assert app.results == [None]

    # Cancel via escape
    screen_esc = PluginInstallModalScreen()
    app_esc = _OverlayHostApp(screen_esc, with_theme=False)
    async with app_esc.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app_esc.results == [None]
