# ==============================================================================
# File: src/monika/interfaces/cli/overlays/command_palette.py
# Description: Quick Command Palette Modal Screen for Monika TUI
# ==============================================================================

"""Quick Command Palette Modal Screen for Monika Textual TUI.

Provides quick fuzzy-like command discovery and dispatch for operator actions.
"""

from __future__ import annotations

from typing import Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList
from textual.widgets.option_list import Option

from monika.interfaces.cli.theme import get_theme


class CommandPaletteModalScreen(ModalScreen[Optional[str]]):
    """Modal screen for searching and executing TUI commands."""

    DEFAULT_CSS = """
    CommandPaletteModalScreen {
        align: center top;
        background: rgba(10, 12, 16, 0.75);
        padding-top: 4;
    }

    #palette_dialog {
        width: 70;
        height: auto;
        max-height: 20;
        padding: 1 2;
    }

    #palette_input {
        margin-bottom: 1;
    }

    #palette_options {
        height: auto;
        max-height: 12;
    }
    """

    def on_mount(self) -> None:
        theme = getattr(self.app, "theme_pack", None) or get_theme()
        dialog = self.query_one("#palette_dialog", Container)
        dialog.styles.background = theme.surface_raised
        dialog.styles.border = ("heavy", theme.border)

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close", show=True),
    ]

    PALETTE_COMMANDS: list[tuple[str, str]] = [
        ("overview", "Go to 1: Overview (Capital)"),
        ("analysis", "Go to 2: Analysis (Journal)"),
        ("signals", "Go to 3: Signals"),
        ("risk", "Go to 4: Risk (Circuit Breakers)"),
        ("performance", "Go to 5: Performance (Lab)"),
        ("market", "Go to 6: Market Macro"),
        ("plugins", "Go to 7: Plugins (Atelier)"),
        ("benchmark", "Go to 8: LLM Benchmark"),
        ("chat", "Go to 9: Chat Console"),
        ("pause", "Pause system trading"),
        ("resume", "Resume system trading"),
        ("kill", "Emergency Kill Switch"),
        ("refresh", "Force immediate data refresh"),
        ("theme", "Switch Theme"),
        ("help", "Open Help & Keyboard Reference"),
        ("quit", "Exit Monika TUI"),
    ]

    def compose(self) -> ComposeResult:
        with Container(id="palette_dialog"):
            yield Label("[bold cyan]COMMAND PALETTE[/] [dim](Type to filter, Enter to select, Esc to close)[/]")
            yield Input(placeholder="Type command...", id="palette_input")
            yield OptionList(
                *[Option(f"{cmd}: {desc}", id=cmd) for cmd, desc in self.PALETTE_COMMANDS],
                id="palette_options",
            )

    def on_input_changed(self, event: Input.Changed) -> None:
        query = event.value.strip().lower()
        options = self.query_one("#palette_options", OptionList)
        options.clear_options()
        for cmd, desc in self.PALETTE_COMMANDS:
            if not query or query in cmd.lower() or query in desc.lower():
                options.add_option(Option(f"{cmd}: {desc}", id=cmd))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        opt_id = event.option.id
        self.dismiss(str(opt_id) if opt_id else None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        options = self.query_one("#palette_options", OptionList)
        if options.option_count > 0:
            highlighted = options.highlighted
            idx = highlighted if highlighted is not None else 0
            opt = options.get_option_at_index(idx)
            self.dismiss(str(opt.id) if opt.id else None)
        else:
            self.dismiss(event.value.strip() or None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)
