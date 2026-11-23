# ==============================================================================
# File: src/monika/interfaces/cli/overlays/help_modal.py
# Description: Textual Modal Screen for Monika TUI Keyboard & Command Reference
# ==============================================================================

"""Interactive Help & Keyboard Reference Modal Screen (TUI-10).

Provides a clean modal overlay showing all shortcuts, canonical chapters (1-5),
emergency controls (F9/F8), and CLI commands. Closes on Escape, q, or Enter.
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Label, Static


class HelpModalScreen(ModalScreen[None]):
    """Modal screen displaying keyboard shortcuts and command reference."""

    DEFAULT_CSS = """
    HelpModalScreen {
        align: center middle;
        background: rgba(10, 12, 16, 0.82);
    }

    #help_dialog {
        width: 92%;
        max-width: 78;
        height: auto;
        max-height: 85%;
        background: #141820;
        border: heavy #2d3748;
        padding: 1 2;
    }

    #help_title {
        text-align: center;
        width: 100%;
        text-style: bold;
        color: #f0f6fc;
        padding-bottom: 1;
        border-bottom: solid #2d3748;
    }

    #help_scroll {
        height: auto;
        max-height: 24;
        margin: 1 0;
    }

    .help_section {
        margin-bottom: 1;
    }

    .section_heading {
        text-style: bold;
        color: #38bdf8;
        padding-bottom: 0;
    }

    .help_entry {
        padding-left: 2;
        color: #e2e8f0;
    }

    #help_buttons {
        width: 100%;
        align: center middle;
        padding-top: 1;
        border-top: solid #2d3748;
    }

    #btn_close {
        min-width: 20;
    }
    """

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close", show=True),
        Binding("q", "dismiss_modal", "Close", show=True),
        Binding("enter", "dismiss_modal", "Close", show=True),
    ]

    def action_dismiss_modal(self) -> None:
        """Dismiss the help modal screen."""
        self.dismiss(None)

    def compose(self) -> ComposeResult:
        with Container(id="help_dialog"):
            yield Label("MONIKA TUI // KEYBOARD SHORTCUTS & COMMAND PALETTE", id="help_title")
            with VerticalScroll(id="help_scroll"):
                with Vertical(classes="help_section"):
                    yield Label("[bold cyan]CANONICAL CHAPTERS (KEYS 1-5)[/]", classes="section_heading")
                    yield Static(
                        " • [bold white]1[/]  Overview       [dim]I. Capital — Positions & dispatch ledger[/]\n"
                        " • [bold white]2[/]  Analysis       [dim]II. Journal — Multi-agent pipeline tree[/]\n"
                        " • [bold white]3[/]  Risk           [dim]III. Risk — Real-time risk gate & limits[/]\n"
                        " • [bold white]4[/]  Performance    [dim]IV. Lab — PnL curve & quantitative stats[/]\n"
                        " • [bold white]5[/]  Plugins        [dim]V. Atelier — Plug-in harness & marketplace[/]\n"
                        " • [bold white]6[/]  Signals        [dim]Real-time MT5 signals & reasoning audit[/]\n"
                        " • [bold white]7[/]  Chat           [dim]Autonomous AI Desk Console[/]\n"
                        " • [bold white]8[/]  Market         [dim]Macro calendar, sentiment & yield curve[/]\n"
                        " • [bold white]9[/]  Benchmark      [dim]LLM lab & model leaderboard[/]\n"
                        " • [bold white]F2–F7[/] Quick Tabs   [dim]F2 Desk · F3 Intel · F4 Perf · F5 Chat · F6 Plugins · F7 Market[/]\n"
                        " • [bold white]Tab[/] / [bold white]Shift+Tab[/] Cycle active workspace tab",
                        classes="help_entry",
                    )
                with Vertical(classes="help_section"):
                    yield Label("[bold red]EMERGENCY & SAFETY CONTROLS[/]", classes="section_heading")
                    yield Static(
                        " • [bold red]F9[/] / [bold red]k[/]          Emergency Halt / Kill Switch (HITL confirmation)\n"
                        " • [bold yellow]F8[/] / [bold yellow]p[/]          Pause / Resume system trading proposals\n"
                        " • [bold white]q[/] / [bold white]Ctrl+C[/]     Clean exit from terminal dashboard",
                        classes="help_entry",
                    )
                with Vertical(classes="help_section"):
                    yield Label("[bold green]INTERACTIVE ACTIONS[/]", classes="section_heading")
                    yield Static(
                        " • [bold white]F1[/] / [bold white]?[/]          Show this help & shortcuts reference\n"
                        " • [bold white]Ctrl+P[/]          Open Command Palette modal\n"
                        " • [bold white]c[/]               Full-screen interactive desk chat console\n"
                        " • [bold white]t[/]               Toggle ON/OFF selected plugin (Plugins tab)\n"
                        " • [bold white]i[/]               Install new plugin via pip (Plugins tab)\n"
                        " • [bold white]r[/]               Force immediate data refresh\n"
                        " • [bold white]:[/]               Focus interactive command bar\n"
                        " • [bold white]Alt+Up[/]          Restore queued message from busy buffer",
                        classes="help_entry",
                    )
                with Vertical(classes="help_section"):
                    yield Label("[bold magenta]COMMAND BAR SHORTCUTS (TYPE ':')[/]", classes="section_heading")
                    yield Static(
                        " • [bold white]:status[/] / [bold white]:s[/]       Display real-time telemetry & metrics\n"
                        " • [bold white]:pause[/] / [bold white]:res[/]      Pause or resume automated trading\n"
                        " • [bold white]:kill[/]              Emergency kill switch trigger\n"
                        " • [bold white]:chat <msg>[/]        Send instruction to desk agent\n"
                        " • [bold white]:theme <name>[/]      Switch UI theme pack\n"
                        " • [bold white]:steer <msg>[/]       Inject mid-stream guidance\n"
                        " • [bold white]:queue <msg>[/]       Queue follow-up directive\n"
                        " • [bold white]:plugin toggle <id>[/] Toggle plugin state\n"
                        " • [bold white]:plugin install <pkg>[/] Install plugin via pip\n"
                        " • [bold white]:config [path][/]     Inspect runtime configuration\n"
                        " • [bold white]:clear[/]             Clear activity telegraph log\n"
                        " • [bold white]:quit[/] / [bold white]:q[/]         Exit Monika TUI",
                        classes="help_entry",
                    )
            with Horizontal(id="help_buttons"):
                yield Button("Close (Esc)", variant="primary", id="btn_close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn_close":
            self.dismiss(None)
