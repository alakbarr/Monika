# ==============================================================================
# File: src/monika/interfaces/cli/overlays/plugin_install_modal.py
# Description: Textual Modal Screen for Installing Monika Plugins via Pip
# ==============================================================================

"""Interactive Modal Dialog for Installing Third-Party & Community Plugins into Monika."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, RichLog, Static

from monika.application.plugins.engine.installer import (
    get_community_catalog,
    run_pip_install,
    validate_package_spec,
)
from monika.interfaces.cli.theme import ThemePack, get_theme

logger = logging.getLogger("TradingAgent.TUI")


class PluginInstallModalScreen(ModalScreen[Optional[bool]]):
    """Modal dialog allowing operator to input a package name or pick a preset catalog plugin."""

    DEFAULT_CSS = """
    PluginInstallModalScreen {
        align: center middle;
        background: rgba(10, 12, 16, 0.78);
    }

    #plugin_install_dialog {
        width: 92%;
        max-width: 78;
        height: auto;
        max-height: 88%;
        padding: 1 2;
    }

    #plugin_title {
        text-align: center;
        width: 100%;
        text-style: bold;
        padding-bottom: 1;
    }

    #install_desc {
        padding: 1 0;
    }

    #preset_container {
        padding: 1;
        margin-bottom: 1;
        height: auto;
    }

    .preset_header {
        text-style: bold;
        margin-bottom: 1;
    }

    .preset_item {
        padding: 0 1;
    }

    #pkg_input {
        margin: 1 0;
    }

    #install_log {
        height: 8;
        margin: 1 0;
        padding: 0 1;
    }

    #plugin_buttons {
        width: 100%;
        align: center middle;
        height: auto;
        margin-top: 1;
    }

    #plugin_buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
        Binding("alt+1", "select_preset_1", "Preset 1", show=False),
        Binding("alt+2", "select_preset_2", "Preset 2", show=False),
        Binding("alt+3", "select_preset_3", "Preset 3", show=False),
        Binding("alt+4", "select_preset_4", "Preset 4", show=False),
    ]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.catalog = get_community_catalog()[:4]
        self._is_busy = False

    def _active_theme(self) -> ThemePack:
        try:
            pack = getattr(self.app, "theme_pack", None)
            if isinstance(pack, ThemePack):
                return pack
        except Exception as exc:
            logger.debug("Plugin install modal theme lookup fell back to default: %s", exc)
        return get_theme()

    def compose(self) -> ComposeResult:
        t = self._active_theme()
        with Vertical(id="plugin_install_dialog"):
            yield Static(r"⚙ \[PLUGIN] MONIKA EXTENSION HARNESS INSTALLER", id="plugin_title")
            yield Static(
                f"[{t.text}]Install verified community packages, Git repositories, or local .whl packages into Monika's virtualenv.[/]",
                id="install_desc",
            )

            with Vertical(id="preset_container"):
                yield Static(
                    f"[bold {t.accent}]CURATED CATALOG PRESETS (Press \\[Alt+1] - \\[Alt+4] to auto-fill):[/]",
                    classes="preset_header",
                )
                for i, item in enumerate(self.catalog, start=1):
                    yield Static(
                        f" [{t.muted}]\\[Alt+{i}][/] [{t.text}]{item['name']} ({item['package']}) — {item['category']}[/]",
                        classes="preset_item",
                    )

            yield Input(
                placeholder="Enter package name: e.g. monika-plugin-deepseek or https://github.com/...",
                id="pkg_input",
            )

            yield RichLog(id="install_log", wrap=True, highlight=True, markup=True)

            with Horizontal(id="plugin_buttons"):
                yield Button("✓ Install via pip", variant="primary", id="btn_run_install")
                yield Button("Cancel / Close [Esc]", variant="default", id="btn_close_install")

    def on_mount(self) -> None:
        log = self.query_one("#install_log", RichLog)
        log.write(r"[dim]Ready. Enter package specification above or press \[Alt+1]-\[Alt+4] to select a preset.[/dim]")
        self.query_one("#pkg_input", Input).focus()

    def action_select_preset_1(self) -> None:
        if len(self.catalog) >= 1:
            self._fill_package(self.catalog[0]["package"])

    def action_select_preset_2(self) -> None:
        if len(self.catalog) >= 2:
            self._fill_package(self.catalog[1]["package"])

    def action_select_preset_3(self) -> None:
        if len(self.catalog) >= 3:
            self._fill_package(self.catalog[2]["package"])

    def action_select_preset_4(self) -> None:
        if len(self.catalog) >= 4:
            self._fill_package(self.catalog[3]["package"])

    def _fill_package(self, pkg_name: str) -> None:
        t = self._active_theme()
        inp = self.query_one("#pkg_input", Input)
        inp.value = pkg_name
        inp.cursor_position = len(pkg_name)
        log = self.query_one("#install_log", RichLog)
        log.write(f"[{t.accent}]Selected preset:[/] {pkg_name}")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "btn_close_install":
            self.dismiss(None)
        elif button_id == "btn_run_install":
            await self._execute_install()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        await self._execute_install()

    async def _execute_install(self) -> None:
        if self._is_busy:
            return
        t = self._active_theme()
        inp = self.query_one("#pkg_input", Input)
        pkg = inp.value.strip()
        log = self.query_one("#install_log", RichLog)

        if not pkg:
            log.write(f"[bold {t.loss}]Error:[/] Package specification cannot be empty.")
            return

        valid, err = validate_package_spec(pkg)
        if not valid:
            log.write(f"[bold {t.loss}]Validation Rejected:[/] {err}")
            return

        self._is_busy = True
        btn_run = self.query_one("#btn_run_install", Button)
        btn_run.disabled = True
        log.write(f"[bold {t.accent}]Starting pip install:[/] {pkg}...")
        log.write("[dim]Executing in Monika virtualenv (non-blocking)...[/dim]")

        success, output = await asyncio.to_thread(run_pip_install, pkg)

        for line in output.splitlines():
            if "Successfully installed" in line:
                log.write(f"[bold {t.profit}]{line}[/]")
            elif "ERROR" in line or "error" in line.lower():
                log.write(f"[{t.loss}]{line}[/]")
            else:
                log.write(f"[dim]{line}[/]")

        if success:
            log.write(f"[bold {t.profit}]✓ Installation succeeded![/] Press \\[Esc] or Close to return.")
            btn_run.label = "✓ Installed"
        else:
            log.write(f"[bold {t.loss}]✗ Installation failed.[/] Check error details above.")
            btn_run.disabled = False
            btn_run.label = "Retry Install"

        self._is_busy = False

    def action_cancel(self) -> None:
        self.dismiss(None)
